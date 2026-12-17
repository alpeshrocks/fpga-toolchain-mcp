`timescale 1ns / 1ps
module hidden_tb;
    reg         clk = 1'b0;
    reg         rst = 1'b1;
    wire [15:0] count;
    wire        tenth;
    integer     errors = 0;
    integer     cycle;
    integer     model = 0;

    decade_marker dut (.clk(clk), .rst(rst), .count(count), .tenth(tenth));

    always #5 clk = ~clk;

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        for (cycle = 0; cycle < 60050; cycle = cycle + 1) begin
            if (count !== model[15:0]) begin
                $display("FAIL: cycle %0d count=%0d expected=%0d at t=%0t", cycle, count, model, $time);
                errors = errors + 1;
            end
            if (tenth !== ((model % 10) == 9)) begin
                $display("FAIL: cycle %0d count=%0d tenth=%b at t=%0t", cycle, count, tenth, $time);
                errors = errors + 1;
            end
            if (errors > 20) begin
                $display("FAIL: too many errors, stopping");
                $finish;
            end
            model = (model == 59999) ? 0 : model + 1;
            @(posedge clk);
            #1;
        end
        rst = 1'b1;
        @(posedge clk);
        #1 rst = 1'b0;
        if (count !== 16'd0 || tenth !== 1'b0) begin
            $display("FAIL: after reset count=%0d tenth=%b at t=%0t", count, tenth, $time);
            errors = errors + 1;
        end
        repeat (9) @(posedge clk);
        #1;
        if (count !== 16'd9 || tenth !== 1'b1) begin
            $display("FAIL: nine cycles after reset count=%0d tenth=%b at t=%0t", count, tenth, $time);
            errors = errors + 1;
        end
        if (errors == 0) $display("PASS: decade_marker");
        $finish;
    end
endmodule
