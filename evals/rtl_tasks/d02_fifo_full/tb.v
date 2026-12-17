`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg        push = 1'b0;
    reg        pop = 1'b0;
    reg  [7:0] din = 8'd0;
    wire [7:0] dout;
    wire       full;
    wire       empty;
    integer    errors = 0;
    integer    i;

    small_fifo dut (
        .clk(clk), .rst(rst), .push(push), .pop(pop), .din(din),
        .dout(dout), .full(full), .empty(empty)
    );

    always #5 clk = ~clk;

    task flags(input expected_full, input expected_empty, input [255:0] what);
        begin
            if (full !== expected_full || empty !== expected_empty) begin
                $display("FAIL: %0s: full=%b empty=%b expected full=%b empty=%b at t=%0t",
                         what, full, empty, expected_full, expected_empty, $time);
                errors = errors + 1;
            end
        end
    endtask

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        flags(1'b0, 1'b1, "empty after reset");
        for (i = 0; i < 4; i = i + 1) begin
            flags(1'b0, i == 0, "room before the fourth push");
            din = 8'h10 + i[7:0];
            push = 1'b1;
            @(posedge clk);
            #1 push = 1'b0;
        end
        flags(1'b1, 1'b0, "full after four pushes");
        din = 8'hEE; push = 1'b1;
        @(posedge clk);
        #1 push = 1'b0;
        flags(1'b1, 1'b0, "a push when full is ignored");
        for (i = 0; i < 4; i = i + 1) begin
            if (dout !== 8'h10 + i[7:0]) begin
                $display("FAIL: pop %0d returned %h expected %h at t=%0t", i, dout, 8'h10 + i[7:0], $time);
                errors = errors + 1;
            end
            pop = 1'b1;
            @(posedge clk);
            #1 pop = 1'b0;
        end
        flags(1'b0, 1'b1, "empty after four pops");
        pop = 1'b1;
        @(posedge clk);
        #1 pop = 1'b0;
        flags(1'b0, 1'b1, "a pop when empty is ignored");
        din = 8'h77; push = 1'b1;
        @(posedge clk);
        #1 din = 8'h78; pop = 1'b1;
        if (dout !== 8'h77) begin
            $display("FAIL: dout=%h expected 77 at t=%0t", dout, $time);
            errors = errors + 1;
        end
        @(posedge clk);
        #1 push = 1'b0; pop = 1'b0;
        flags(1'b0, 1'b0, "push and pop together keep the level");
        if (dout !== 8'h78) begin
            $display("FAIL: dout=%h expected 78 at t=%0t", dout, $time);
            errors = errors + 1;
        end
        if (errors == 0) $display("PASS: small_fifo");
        $finish;
    end
endmodule
