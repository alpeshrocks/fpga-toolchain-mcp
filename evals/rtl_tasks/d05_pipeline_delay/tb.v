`timescale 1ns / 1ps
module hidden_tb;
    reg        clk = 1'b0;
    reg        rst = 1'b1;
    reg  [7:0] din = 8'd0;
    wire [7:0] dout;
    integer    errors = 0;
    integer    i;
    reg  [7:0] sent [0:15];

    delay_line dut (.clk(clk), .rst(rst), .din(din), .dout(dout));

    always #5 clk = ~clk;

    initial begin
        repeat (2) @(posedge clk);
        #1 rst = 1'b0;
        for (i = 0; i < 16; i = i + 1) begin
            sent[i] = 8'h21 + (i[7:0] * 8'd7);
            din = sent[i];
            @(posedge clk);
            #1;
            if (i >= 2) begin
                if (dout !== sent[i - 2]) begin
                    $display("FAIL: cycle %0d dout=%h expected=%h (input of three edges ago) at t=%0t",
                             i, dout, sent[i - 2], $time);
                    errors = errors + 1;
                end
            end else if (dout !== 8'd0) begin
                $display("FAIL: cycle %0d dout=%h expected 00 while the line fills at t=%0t", i, dout, $time);
                errors = errors + 1;
            end
        end
        if (errors == 0) $display("PASS: delay_line");
        $finish;
    end
endmodule
