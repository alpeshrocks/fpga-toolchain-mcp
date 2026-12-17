module gray_counter (
    input  wire       clk,
    input  wire       rst,
    input  wire       en,
    output wire [3:0] gray
);
    reg [3:0] binary;

    always @(posedge clk) begin
        if (rst)
            binary <= 4'd0;
        else if (en)
            binary <= binary + 4'd1;
    end

    assign gray = binary ^ (binary >> 1);
endmodule
